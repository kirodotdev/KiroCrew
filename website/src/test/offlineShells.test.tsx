/**
 * A tinted box that holds one ErrorNotice hides WITH that notice while the
 * gateway is unreachable and the offline band is drawn (#34355), and stays with
 * it when the notice stays. A notice hides offline only when its failure came
 * from a gateway call (recorded as `source: 'api'`, as `api/client.ts` does);
 * a box left around a hidden notice would be an empty amber or red frame, so
 * each box is wrapped in `OnlineOnly` with the notice's own message.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'

import DirectDeployFlow from '../components/DirectDeployFlow'
import VoicePlaybackNotice from '../components/VoicePlaybackNotice'
import type { useDirectDeploy } from '../hooks/useDirectDeploy'
import { reportVoiceFailure } from '../lib/voiceFailure'
import {
  __resetErrorJournalForTests,
  __resetGatewayConnectedForTests,
  recordError,
  registerOfflineBand,
  setGatewayConnected,
} from '../utils/errorReport'

vi.mock('../components/AskAgentButton', () => ({ default: () => null }))

let unmountBand: () => void
beforeEach(() => {
  __resetErrorJournalForTests()
  __resetGatewayConnectedForTests()
  unmountBand = registerOfflineBand()
})
afterEach(() => {
  cleanup()
  unmountBand()
  __resetGatewayConnectedForTests()
  __resetErrorJournalForTests()
})

/** Record `message` as a failed gateway call, as the api client does. */
function gatewayFailed(message: string) {
  recordError({ source: 'api', message, status: 409, endpoint: '/api/deploy-web/deploy' })
}

function goOffline() {
  act(() => { setGatewayConnected(false) })
}

/* ── DirectDeployFlow: the amber refusal boxes ── */

type Flow = ReturnType<typeof useDirectDeploy>
type Phase = Flow['phase']

const PREVIEW = {
  content_digest: 'sha256:d', profile: 'ship', region: 'us-west-2',
  bytes: 100, scan: 'clean', site_id: 'shopfront',
}

/** A flow whose phase is fixed, with every callback a spy. */
function flowAt(phase: Phase) {
  return {
    phase,
    ttlHours: 72,
    setTtlHours: vi.fn(),
    setPhase: vi.fn(),
    start: vi.fn(),
    confirm: vi.fn(),
    reset: vi.fn(),
    busy: false,
    needsAgent: false,
  } as unknown as Flow
}

function renderAt(phase: Phase) {
  return render(<DirectDeployFlow slug="shopfront" flow={flowAt(phase)} profile="ship" />)
}

describe('DirectDeployFlow hides a refusal box with its notice offline', () => {
  it('hides the whole scan-blocked box, leaving no empty amber frame', () => {
    gatewayFailed('internal-hostname in build/app.js:3')
    const { container } = renderAt({
      kind: 'scan-blocked',
      block: { findings: 'internal-hostname in build/app.js:3', count: 1, credential: false },
      preview: PREVIEW,
    } as Phase)
    expect(container.querySelector('.bg-warn-subtle')).not.toBeNull()
    expect(screen.getByText(/internal-hostname in build\/app\.js:3/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Deploy anyway/i })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Cancel/i })).toBeInTheDocument()
    goOffline()
    expect(container.querySelector('.bg-warn-subtle')).toBeNull()
    expect(screen.queryByText(/internal-hostname/)).toBeNull()
    expect(screen.queryByRole('button', { name: /Deploy anyway/i })).toBeNull()
    expect(screen.queryByRole('button', { name: /Cancel/i })).toBeNull()
  })

  it('hides the whole reaper_required box, leaving no empty amber frame', () => {
    gatewayFailed('Your AWS account has no auto-cleanup installed yet.')
    const { container } = renderAt({
      kind: 'refused',
      refusal: {
        code: 'reaper_required',
        error: 'Your AWS account has no auto-cleanup installed yet.',
        details: 'kirocrew-deploy-base',
        remediation: '/s/install-reaper.sh --profile ship',
      },
      preview: PREVIEW,
    } as Phase)
    expect(container.querySelector('.bg-warn-subtle')).not.toBeNull()
    expect(screen.getByText(/no auto-cleanup installed/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Deploy as permanent/i })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Cancel/i })).toBeInTheDocument()
    goOffline()
    expect(container.querySelector('.bg-warn-subtle')).toBeNull()
    expect(screen.queryByText(/no auto-cleanup installed/)).toBeNull()
    expect(screen.queryByRole('button', { name: /Deploy as permanent/i })).toBeNull()
    expect(screen.queryByRole('button', { name: /Cancel/i })).toBeNull()
  })

  it('keeps the whole box, notice and frame together, when nothing recorded its failure', () => {
    const { container } = renderAt({
      kind: 'scan-blocked',
      block: { findings: 'internal-hostname in build/app.js:3', count: 1, credential: false },
      preview: PREVIEW,
    } as Phase)
    goOffline()
    expect(container.querySelector('.bg-warn-subtle')).not.toBeNull()
    expect(screen.getByText(/internal-hostname in build\/app\.js:3/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Deploy anyway/i })).toBeInTheDocument()
  })
})

/* ── VoicePlaybackNotice: the red playback box ── */

describe('VoicePlaybackNotice keeps its red box with its notice offline', () => {
  it('keeps the whole voice-playback-error box, as its notice stays', () => {
    // A playback failure is pinned to a `system` report, not a gateway call's,
    // so its notice stays offline and its box with it.
    render(<MemoryRouter><VoicePlaybackNotice slot="chat-a" /></MemoryRouter>)
    act(() => { reportVoiceFailure({ slot: 'chat-a', code: 'voice_synthesis_failed' }) })
    expect(screen.getByTestId('voice-playback-error')).toHaveTextContent('Read aloud failed')
    goOffline()
    expect(screen.getByTestId('voice-playback-error')).toHaveTextContent('Read aloud failed')
  })
})
