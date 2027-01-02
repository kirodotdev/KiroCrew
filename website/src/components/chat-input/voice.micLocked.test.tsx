// The mic of a box that locks, such as a workflow step's reply box while its reply is on
// its way: a recording can always be ended, and none starts on a locked box.
import { expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import { MicButton } from './VoiceControls'

const mic = (voiceRecording: boolean, onVoiceToggle: () => void) => (
  <MicButton
    voiceHoldMode={false}
    voiceRecording={voiceRecording}
    micIsModeSwitch={false}
    transcribeInFlight={false}
    micHeldElsewhere={false}
    micBlocked={false}
    toggleVoiceMode={vi.fn()}
    onVoiceToggle={onVoiceToggle}
    onVoicePrewarm={undefined}
    disabled
    optimizing={false}
    micLabel="Voice"
  />
)

it('ends a recording on a box that locked meanwhile, and starts none there', () => {
  // Given: a box that locked while it records
  const toggle = vi.fn()
  const view = render(mic(true, toggle))
  // When: the person presses the mic
  fireEvent.click(screen.getByRole('button', { name: 'Voice' }))
  // Then: the recording ends
  expect(toggle).toHaveBeenCalledTimes(1)
  // and the mic of the locked box takes no new press
  view.rerender(mic(false, toggle))
  expect(screen.getByRole('button', { name: 'Voice' })).toBeDisabled()
})
