import { describe, it, expect, vi, afterEach } from 'vitest'
import { render, screen, fireEvent, act } from '@testing-library/react'
import VoiceStatusBar from '../components/VoiceStatusBar'

describe('VoiceStatusBar', () => {
  afterEach(() => {
    vi.useRealTimers()
  })

  it('renders nothing when idle and error-free', () => {
    const { container } = render(<VoiceStatusBar recording={false} level={0} />)
    expect(container).toBeEmptyDOMElement()
  })

  it('does not mount or expose the silent drain until its visual delay ends', () => {
    vi.useFakeTimers()
    vi.stubGlobal('matchMedia', (query: string) => ({
      matches: false,
      media: query,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    }))
    try {
      render(
        <VoiceStatusBar
          recording={false}
          level={0}
          draining
          onCancelDrain={vi.fn()}
          onSelectDevice={vi.fn()}
        />,
      )
      expect(screen.queryByTestId('voice-status-draining')).toBeNull()
      expect(screen.queryByRole('button', { name: 'Discard dictation' })).toBeNull()
      act(() => { vi.advanceTimersByTime(799) })
      expect(screen.queryByTestId('voice-status-draining')).toBeNull()
      act(() => { vi.advanceTimersByTime(1) })
      expect(screen.getByTestId('voice-status-draining')).toBeVisible()
      expect(screen.getByRole('button', { name: 'Discard dictation' })).toBeVisible()
    } finally {
      vi.useRealTimers()
      vi.unstubAllGlobals()
    }
  })

  it('shows the drain immediately without motion when reduced motion is requested', () => {
    vi.stubGlobal('matchMedia', (query: string) => ({
      matches: query === '(prefers-reduced-motion: reduce)',
      media: query,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    }))
    try {
      render(
        <VoiceStatusBar
          recording={false}
          level={0}
          draining
          onCancelDrain={vi.fn()}
          onSelectDevice={vi.fn()}
        />,
      )
      expect(screen.getByTestId('voice-status-draining')).toBeVisible()
    } finally {
      vi.unstubAllGlobals()
    }
  })

  it('says transcription is under way once the dictation has produced words, and shows the wait moving', () => {
    vi.useFakeTimers()
    vi.stubGlobal('matchMedia', (query: string) => ({
      matches: query === '(prefers-reduced-motion: reduce)',
      media: query,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    }))
    try {
      const props = { recording: false, level: 0, draining: true, onCancelDrain: vi.fn(), onSelectDevice: vi.fn() }
      const { rerender } = render(<VoiceStatusBar {...props} />)
      const strip = () => screen.getByTestId('voice-status-draining')
      expect(strip()).toHaveTextContent('Getting ready to transcribe your dictation.')
      expect(screen.getByTestId('voice-drain-elapsed').textContent).toBe('0:00')
      act(() => { vi.advanceTimersByTime(12_000) })
      expect(screen.getByTestId('voice-drain-elapsed').textContent).toBe('0:12')

      rerender(<VoiceStatusBar {...props} transcribing />)
      expect(strip()).toHaveTextContent('Transcribing your dictation.')
      expect(strip()).not.toHaveTextContent('Getting ready')
      expect(screen.getByTestId('voice-drain-elapsed').textContent).toBe('0:12')

      // A drain that ends and a new one that begins starts its clock over.
      rerender(<VoiceStatusBar {...props} draining={false} />)
      rerender(<VoiceStatusBar {...props} />)
      expect(screen.getByTestId('voice-drain-elapsed').textContent).toBe('0:00')
    } finally {
      vi.useRealTimers()
      vi.unstubAllGlobals()
    }
  })

  it('keeps the drain clock running when the motion preference changes mid-wait', () => {
    vi.useFakeTimers()
    const mq = { matches: true, media: '', addEventListener: vi.fn(), removeEventListener: vi.fn() }
    vi.stubGlobal('matchMedia', () => mq)
    try {
      render(<VoiceStatusBar recording={false} level={0} draining onCancelDrain={vi.fn()} onSelectDevice={vi.fn()} />)
      act(() => { vi.advanceTimersByTime(12_000) })
      expect(screen.getByTestId('voice-drain-elapsed').textContent).toBe('0:12')

      mq.matches = false
      act(() => { for (const [, onChange] of mq.addEventListener.mock.calls) onChange() })
      // Past the notice's delay, then long enough for the clock to tick again.
      act(() => { vi.advanceTimersByTime(1_000) })
      act(() => { vi.advanceTimersByTime(1_000) })
      expect(screen.getByTestId('voice-drain-elapsed').textContent).toBe('0:14')
    } finally {
      vi.useRealTimers()
      vi.unstubAllGlobals()
    }
  })

  it('keeps explaining the model load after capture ends', () => {
    // The mic is released the moment the key comes up, but the retained audio is
    // still waiting on the model. An empty strip here is a composer that looks
    // broken for as long as the load takes.
    render(<VoiceStatusBar recording={false} level={0} download={{ done: 0, total: 0, stage: 'preparing' }} />)
    expect(screen.getByTestId('voice-status-download').textContent).toContain('Loading the speech model…')
    expect(screen.queryByText('Recording')).toBeNull()
  })

  it('promises the released utterance is kept, only after capture ends', () => {
    // Without this the wait is indistinguishable from having lost the sentence,
    // and the sensible response to that is to give up and retype it.
    const { unmount } = render(
      <VoiceStatusBar recording={false} level={0} download={{ done: 0, total: 0, stage: 'preparing' }} />,
    )
    expect(screen.getByTestId('voice-status-download').textContent)
      .toContain('Your dictation is kept and will be transcribed.')
    unmount()

    // Not while the mic is live: nothing looks lost yet, and the recording row
    // has to keep the controls that end the recording on it.
    render(<VoiceStatusBar recording level={0.5} download={{ done: 0, total: 0, stage: 'preparing' }} />)
    expect(screen.queryByText(/Your dictation is kept/)).toBeNull()
  })

  it('keeps explaining the weight fetch after capture ends', () => {
    render(<VoiceStatusBar recording={false} level={0} download={{ done: 5000000, total: 10000000, stage: 'downloading' }} />)
    expect(screen.getByTestId('voice-status-download').textContent).toContain('Downloading the speech model')
  })

  it('prefers the model line over an idle notice while the model is still working', () => {
    // The load is why nothing has arrived yet; the idle notice is about a mic
    // the user is not waiting on.
    render(
      <VoiceStatusBar
        recording={false}
        level={0}
        download={{ done: 0, total: 0, stage: 'preparing' }}
        notice={{ text: 'Dictation added to your message', tone: 'ok' }}
      />,
    )
    expect(screen.getByTestId('voice-status-download').textContent).toContain('Loading the speech model…')
    expect(screen.queryByText('Dictation added to your message')).toBeNull()
  })

  it('prefers a mic error over the model line', () => {
    render(
      <VoiceStatusBar
        recording={false}
        level={0}
        download={{ done: 0, total: 0, stage: 'preparing' }}
        error="Microphone permission denied."
      />,
    )
    expect(screen.getByText('Microphone permission denied.')).toBeTruthy()
    expect(screen.queryByTestId('voice-status-download')).toBeNull()
  })

  it('shows the recording indicator with the active mic name while recording', () => {
    render(<VoiceStatusBar recording level={0.5} deviceLabel="MacBook Pro Microphone" />)
    expect(screen.getByText('Recording')).toBeTruthy()
    expect(screen.getByText('MacBook Pro Microphone')).toBeTruthy()
  })

  it('falls back to "Default microphone" when no device label is known', () => {
    render(<VoiceStatusBar recording level={0.2} />)
    expect(screen.getByText('Default microphone')).toBeTruthy()
  })

  it('shows how long the recording has run, only while recording', () => {
    const { rerender } = render(<VoiceStatusBar recording level={0.2} />)
    expect(screen.getByTestId('voice-recording-elapsed').textContent).toBe('0:00')
    // Capture is over: the strip that explains the wait has no clock, since
    // nothing is being recorded any more.
    rerender(<VoiceStatusBar recording={false} level={0} download={{ done: 0, total: 0, stage: 'preparing' }} />)
    expect(screen.queryByTestId('voice-recording-elapsed')).toBeNull()
  })

  it('shows no elapsed time beside a mic error', () => {
    render(<VoiceStatusBar recording level={0.2} error="Microphone permission denied" />)
    expect(screen.queryByTestId('voice-recording-elapsed')).toBeNull()
  })

  it('shows a dismissible error and prefers it over the recording indicator', () => {
    const onDismissError = vi.fn()
    render(
      <VoiceStatusBar recording level={0.5} error="Microphone permission denied." onDismissError={onDismissError} />,
    )
    expect(screen.getByText('Microphone permission denied.')).toBeTruthy()
    expect(screen.queryByText('Recording')).toBeNull()
    fireEvent.click(screen.getByLabelText('Dismiss'))
    expect(onDismissError).toHaveBeenCalledTimes(1)
  })

  it('renders the notice action label as a button inside the sentence', () => {
    const onClick = vi.fn()
    render(
      <VoiceStatusBar recording={false} level={0} notice={{ text: 'Microphone in use in kirocrew', tone: 'muted', action: { label: 'kirocrew', onClick } }} />,
    )
    const notice = screen.getByTestId('voice-status-notice')
    expect(notice).toHaveTextContent('Microphone in use in kirocrew')
    fireEvent.click(screen.getByRole('button', { name: 'kirocrew' }))
    expect(onClick).toHaveBeenCalledTimes(1)
  })

  it('keeps the quotation marks around the name inside the button, so a wrap cannot orphan them', () => {
    const onClick = vi.fn()
    render(
      <VoiceStatusBar recording={false} level={0} notice={{ text: 'Microphone in use in “kirocrew”', tone: 'muted', action: { label: 'kirocrew', onClick } }} />,
    )
    const button = screen.getByRole('button')
    // Word joiners (U+2060) glue the quotes to the name so a wrap cannot split them.
    expect(button.textContent).toBe('“\u2060kirocrew\u2060”')
    expect(screen.getByTestId('voice-status-notice').textContent?.replace(/\u2060/g, '')).toBe('Microphone in use in “kirocrew”')
    fireEvent.click(button)
    expect(onClick).toHaveBeenCalledTimes(1)
  })

  it('keeps the notice plain text when there is no action, or the label is not in the text', () => {
    const { rerender } = render(<VoiceStatusBar recording={false} level={0} notice={{ text: 'Dictation added to your message', tone: 'ok' }} />)
    expect(screen.queryByRole('button')).toBeNull()
    rerender(<VoiceStatusBar recording={false} level={0} notice={{ text: 'Microphone in use elsewhere', tone: 'muted', action: { label: 'kirocrew', onClick: vi.fn() } }} />)
    expect(screen.queryByRole('button')).toBeNull()
    expect(screen.getByTestId('voice-status-notice')).toHaveTextContent('Microphone in use elsewhere')
  })

  it('offers Retry plus one menu holding Save recording and Discard, with Discard as the dismissal', () => {
    const kept = { retryable: true, retry: vi.fn(), save: vi.fn(), discard: vi.fn() }
    const onDismissError = vi.fn()
    render(<VoiceStatusBar recording={false} level={0} error="Transcription request failed." onDismissError={onDismissError} keptRecording={kept} onSelectDevice={vi.fn()} />)
    expect(screen.getByTestId('voice-status-error')).toHaveTextContent('Transcription request failed.')
    // Two controls in the row: Retry and the overflow trigger. The plain ✕
    // would close the notice without saying the recording goes too.
    const row = screen.getByTestId('voice-kept-recording')
    expect(row.querySelectorAll('button')).toHaveLength(2)
    expect(screen.queryByRole('button', { name: /dismiss/i })).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }))
    expect(kept.retry).toHaveBeenCalledTimes(1)

    const more = () => screen.getByRole('button', { name: 'More actions for this recording' })
    fireEvent.keyDown(more(), { key: 'Enter' })
    fireEvent.click(screen.getByRole('menuitem', { name: 'Save recording' }))
    expect(kept.save).toHaveBeenCalledTimes(1)
    fireEvent.keyDown(more(), { key: 'Enter' })
    fireEvent.click(screen.getByRole('menuitem', { name: 'Discard recording' }))
    expect(kept.discard).toHaveBeenCalledTimes(1)
    expect(onDismissError).not.toHaveBeenCalled()
  })

  it('shows Retry disabled while the microphone is held for another capture', () => {
    const kept = { retryable: true, retryDisabled: true, retry: vi.fn(), save: vi.fn(), discard: vi.fn() }
    render(<VoiceStatusBar recording={false} level={0} error="Transcription request failed." keptRecording={kept} onSelectDevice={vi.fn()} />)
    expect(screen.getByRole('button', { name: 'Retry' })).toBeDisabled()
    expect(screen.getByRole('button', { name: 'More actions for this recording' })).toBeEnabled()
  })

  it('offers Save recording and Discard as the row when the gateway refused the audio', () => {
    const kept = { retryable: false, retry: vi.fn(), save: vi.fn(), discard: vi.fn() }
    render(<VoiceStatusBar recording={false} level={0} error="Transcription request failed." keptRecording={kept} onSelectDevice={vi.fn()} />)
    expect(screen.queryByTestId('voice-kept-retry')).toBeNull()
    expect(screen.queryByTestId('voice-kept-more')).toBeNull()
    expect(screen.getByTestId('voice-kept-recording').querySelectorAll('button')).toHaveLength(2)
    fireEvent.click(screen.getByRole('button', { name: 'Save recording' }))
    fireEvent.click(screen.getByRole('button', { name: 'Discard recording' }))
    expect(kept.save).toHaveBeenCalledTimes(1)
    expect(kept.discard).toHaveBeenCalledTimes(1)
  })

  it('keeps the plain dismiss for an error with no recording behind it', () => {
    const onDismissError = vi.fn()
    render(<VoiceStatusBar recording={false} level={0} error="Microphone access was denied." onDismissError={onDismissError} onSelectDevice={vi.fn()} />)
    expect(screen.queryByTestId('voice-kept-recording')).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: /dismiss/i }))
    expect(onDismissError).toHaveBeenCalledTimes(1)
  })
})

describe('VoiceStatusBar mute', () => {
  const noop = () => {}
  it('says Muted, keeps the timer, and offers unmute while muted', () => {
    const onToggleMute = vi.fn()
    render(<VoiceStatusBar recording level={0} muted onToggleMute={onToggleMute} onSelectDevice={noop} />)
    expect(screen.getByText('Muted')).toBeTruthy()
    expect(screen.queryByText('Recording')).toBeNull()
    expect(screen.getByTestId('voice-recording-elapsed')).toBeTruthy()
    const btn = screen.getByTestId('voice-mute-toggle')
    // The name carries the action, so there is no pressed state to contradict it.
    expect(btn.hasAttribute('aria-pressed')).toBe(false)
    expect(btn.getAttribute('aria-label')).toBe('Unmute microphone')
    // A visible word, not only an icon: the device picker beside it is a mic too.
    expect(btn.textContent).toBe('Unmute')
    fireEvent.click(btn)
    expect(onToggleMute).toHaveBeenCalledTimes(1)
  })

  it('offers mute while recording, and no control without a handler', () => {
    const { unmount } = render(<VoiceStatusBar recording level={0.4} onToggleMute={noop} onSelectDevice={noop} />)
    expect(screen.getByText('Recording')).toBeTruthy()
    expect(screen.getByTestId('voice-mute-toggle').getAttribute('aria-label')).toBe('Mute microphone')
    unmount()
    render(<VoiceStatusBar recording level={0.4} onSelectDevice={noop} />)
    expect(screen.queryByTestId('voice-mute-toggle')).toBeNull()
  })

  it('lets the recording row wrap, so a narrow composer keeps the device picker inside', () => {
    // Every child but the picker keeps its width. On one row at 320px (Italian,
    // muted) they pushed the picker past the composer's clipped edge.
    render(<VoiceStatusBar recording level={0} muted onToggleMute={noop} deviceLabel="Mic" onSelectDevice={noop} />)
    const row = screen.getByTestId('voice-mute-toggle').parentElement
    expect(row?.className).toContain('flex-wrap')
  })
})
