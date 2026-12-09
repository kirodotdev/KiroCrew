/**
 * Notices that stay while the gateway is offline (#48925), group 4.
 *
 * While the offline band is on the page an `ErrorNotice` hides only when its
 * failure came from a gateway call (`isGatewayFailure`). A failure the browser
 * or the desktop app produced on its own (the clipboard, a desktop bridge, a
 * media device, a Web Worker) records nothing, so its notice stays: the outage
 * did not cause it, and the band does not speak for it.
 *
 * Each row renders the real component, drives the person's action to its
 * local failure, checks the notice shows, then takes the gateway offline with
 * the band mounted and checks the notice is still there. The one notice that
 * keeps only its local form (the update switches) also records its gateway
 * failure the way `api/client.ts` does (`gatewayFailure`) and checks that this
 * form hides.
 */

// The clipboard helpers resolve false on a refused write and never reject, so
// a refused copy is a resolved false here. The other exports stay real.
vi.mock('../utils/clipboard', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../utils/clipboard')>()),
  copyCode: vi.fn(),
  copyToClipboard: vi.fn(),
}))

// MermaidBlock's own specs stub the renderer and the rasterizer the same way.
vi.mock('mermaid', () => ({ default: { initialize: vi.fn(), render: vi.fn() } }))
vi.mock('html-to-image', () => ({ toBlob: vi.fn() }))

// The session-document path is a launch button only on the gateway's own
// machine (`directLocal`), as SessionDocPath.test.tsx sets it.
vi.mock('../hooks/useBranding', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../hooks/useBranding')>()
  return { ...actual, useBranding: () => ({ ...actual.useBranding(), directLocal: true }) }
})

// A worker pool whose every recovery attempt failed: the lifecycle reports the
// terminal `unavailable` phase. Only the Pierre row imports a module graph that
// constructs it (it stubs `Worker`); every other row sees no Worker API.
const pierreFailure = vi.hoisted(() => ({
  snapshot: {
    phase: 'unavailable' as const,
    generation: 1,
    failure: { classification: 'error' as const, message: 'worker script failed to load', generation: 1, attempt: 3 },
  },
}))
vi.mock('../pierre/workerPoolLifecycle', () => ({
  WorkerPoolLifecycle: class {
    start() {}
    subscribe = () => () => {}
    getSnapshot = () => pierreFailure.snapshot
  },
}))

import { describe, it, expect, vi, beforeEach, afterEach, onTestFinished } from 'vitest'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { createRef, useState } from 'react'
import mermaid from 'mermaid'
import { toBlob } from 'html-to-image'
import { createConnectedTestStore, renderWithProviders } from './helpers'
import { i18nT } from '../i18n/t'
import { api, ApiError, type InstanceView, type LaunchJob, type LaunchTaskReport } from '../api/client'
import { copyCode, copyToClipboard } from '../utils/clipboard'
import { setTerminalEnabledFlag } from '../utils/terminalRegistry'
import { RUN_IN_TERMINAL_RESULT_FALLBACK_MS } from '../utils/fenceShell'
import { __resetPathKindCache } from '../hooks/usePathKind'
import { stubPathKinds } from './pathKindStub'
import {
  __resetErrorJournalForTests,
  __resetGatewayConnectedForTests,
  attachReport,
  recordError,
  registerOfflineBand,
  setGatewayConnected,
} from '../utils/errorReport'
import { GeneralSettings } from '../pages/settings/GeneralSettings'
import RunYourselfCard from '../components/RunYourselfCard'
import MarkdownRenderer from '../components/MarkdownRenderer'
import { CrewRow, TurnUrlField } from '../pages/settings/RemoteCrewPanelCrewRow'
import { registerCrewRowActions } from '../components/remoteCrewRowActions'
import { ToolCallPill } from '../app-sdk/messageRenderers'
import CrashReportNotice from '../components/CrashReportNotice'
import { MicTestStrip } from '../components/MicTestStrip'
import { TailnetDirectLink } from '../components/TailnetDirectLink'
import WebPreviewPanelNativeSurface from '../components/WebPreviewPanelNativeSurface'
import type { useWebPreviewPanelAnnotate } from '../components/useWebPreviewPanelAnnotate'
import type { useNativeBrowser } from '../hooks/useNativeBrowser'
import { SessionDocPath } from '../components/library/LibraryTable'
import { CopyCommandButton } from '../components/settingRef/CopyCommandButton'
import UserMessage from '../pages/chat/UserMessage'
import FargateCrewView from '../pages/members/FargateCrewView'
import { AppAutoDownloadSwitch, UpdateRemindersSwitch } from '../pages/settings/AboutPanelUpdateSwitches'
import { PeopleSources } from '../pages/settings/PeopleSources'
import type { ChatMessage } from '../types'

const goOffline = () => act(() => { setGatewayConnected(false) })

/** A gateway call that failed, as `api/client.ts` reports it: journaled with
 *  source `api` and the report pinned to the thrown error. */
function gatewayFailure(status: number, message: string, endpoint: string): ApiError {
  const err = new ApiError(status, message, '{}')
  return attachReport(err, recordError({ source: 'api', message, status, endpoint }))
}

let unmountBand: () => void
beforeEach(() => {
  __resetErrorJournalForTests()
  __resetGatewayConnectedForTests()
  unmountBand = registerOfflineBand()
  vi.mocked(copyCode).mockReset().mockResolvedValue(false)
  vi.mocked(copyToClipboard).mockReset().mockResolvedValue(false)
})
afterEach(() => {
  cleanup()
  unmountBand()
  __resetGatewayConnectedForTests()
  __resetErrorJournalForTests()
  localStorage.clear()
})

// ── Settings > General > Desktop app: a desktop bridge write that failed ──

describe('GeneralSettings desktop app rows', () => {
  const BRIDGES = ['closeActionAPI', 'trayIconAPI', 'minimizeToTrayAPI'] as const
  const refused = () => Promise.reject(new Error("restricted to the main window's dashboard"))
  const SAVE_FAILED = () => i18nT('pages.settings.displayPanel.keep_running_when_window_closed_save_failed')

  /** A main process whose close button quits, so every row is offered and
   *  unlocked; `failing` names the one bridge whose write is refused. */
  function fakeMain(failing: (typeof BRIDGES)[number]) {
    const w = window as unknown as Record<string, unknown>
    w.closeActionAPI = { get: vi.fn(async () => 'quit'), set: vi.fn(async (v: string) => v) }
    w.trayIconAPI = { get: vi.fn(async () => ({ show: true, canHide: true })), set: vi.fn(async (show: boolean) => ({ show, canHide: true })) }
    w.minimizeToTrayAPI = {
      get: vi.fn(async () => ({ on: false, offered: true, canEnable: true })),
      set: vi.fn(async (on: boolean) => ({ on, offered: true, canEnable: true })),
    }
    ;(w[failing] as { set: unknown }).set = vi.fn(refused)
  }
  afterEach(() => {
    const w = window as unknown as Record<string, unknown>
    for (const bridge of BRIDGES) delete w[bridge]
  })

  it.each([
    ['closeActionAPI', 'Keep running in the background after closing the window'],
    ['trayIconAPI', 'Show tray icon'],
    ['minimizeToTrayAPI', 'Minimize to tray'],
  ] as const)('keeps the refused %s save notice offline', async (bridge, label) => {
    fakeMain(bridge)
    renderWithProviders(<GeneralSettings />, { route: '/settings/general' })
    fireEvent.click(await screen.findByRole('switch', { name: label }))
    expect(await screen.findByText(SAVE_FAILED())).toBeInTheDocument()
    goOffline()
    expect(screen.getByText(SAVE_FAILED())).toBeInTheDocument()
  })
})

// ── Run this yourself card: no terminal answered, or the clipboard refused ──

describe('RunYourselfCard', () => {
  const CODE = 'brew install ripgrep'
  beforeEach(() => { setTerminalEnabledFlag(true) })
  // Unmounted first: the flag is a store the mounted card subscribes to.
  afterEach(() => { cleanup(); setTerminalEnabledFlag(false) })

  it('keeps the terminal-did-not-answer notice offline', () => {
    vi.useFakeTimers()
    onTestFinished(() => vi.useRealTimers())
    renderWithProviders(<RunYourselfCard code={CODE} />)
    fireEvent.click(screen.getByRole('button', { name: 'Run in terminal' }))
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: /^Run( anyway)?$/ }))
    act(() => { vi.advanceTimersByTime(RUN_IN_TERMINAL_RESULT_FALLBACK_MS + 1) })
    expect(screen.getByTestId('run-yourself-run-unanswered')).toBeInTheDocument()
    goOffline()
    expect(screen.getByTestId('run-yourself-run-unanswered')).toBeInTheDocument()
  })

  it('keeps the refused copy notice offline', async () => {
    renderWithProviders(<RunYourselfCard code={CODE} />)
    // The refusal lands after the awaited copy, so the click's act awaits it.
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Copy' })) })
    expect(screen.getByTestId('run-yourself-copy-failed')).toBeInTheDocument()
    goOffline()
    expect(screen.getByTestId('run-yourself-copy-failed')).toBeInTheDocument()
  })
})

// ── Mermaid diagram: a download the browser could not make, a refused copy ──

describe('MermaidBlock', () => {
  const MARKDOWN = '```mermaid\ngraph TD;A-->B\n```'
  // The same empty render the repo's other mermaid tests use.
  const SVG = '<svg></svg>'
  beforeEach(() => {
    vi.mocked(mermaid.render).mockReset().mockResolvedValue({ svg: SVG } as never)
    vi.mocked(toBlob).mockReset().mockRejectedValue(new Error('canvas refused'))
  })

  it('keeps the failed download notice offline', async () => {
    render(<MarkdownRenderer content={MARKDOWN} />)
    await userEvent.click(await screen.findByTestId('mermaid-more-actions'))
    await userEvent.click(await screen.findByRole('menuitem', { name: 'Download PNG' }))
    expect(await screen.findByTestId('mermaid-download-error')).toBeInTheDocument()
    goOffline()
    expect(screen.getByTestId('mermaid-download-error')).toBeInTheDocument()
  })

  it('keeps the refused source copy notice offline', async () => {
    render(<MarkdownRenderer content={MARKDOWN} />)
    fireEvent.click(await screen.findByTestId('mermaid-source-toggle'))
    fireEvent.click(screen.getByTestId('mermaid-copy-source'))
    expect(await screen.findByTestId('mermaid-copy-error')).toBeInTheDocument()
    goOffline()
    expect(screen.getByTestId('mermaid-copy-error')).toBeInTheDocument()
  })
})

// ── Settings > Remote Crew: the turn URL copy, a contributed menu that crashed ──

describe('Remote Crew row', () => {
  it('keeps the refused turn URL copy notice offline', async () => {
    renderWithProviders(<TurnUrlField url="http://127.0.0.1:7790/v1/chat/completions" crewName="copy-crew" />)
    fireEvent.click(screen.getByRole('button', { name: 'Copy the chat API URL of copy-crew' }))
    expect(await screen.findByTestId('turn-url-copy-error')).toBeInTheDocument()
    goOffline()
    expect(screen.getByTestId('turn-url-copy-error')).toBeInTheDocument()
  })

  // Registered once for the file: the registry is a module singleton.
  const Throws = () => { throw new Error('edition bug') }
  registerCrewRowActions({ provisionerId: 'kept_g4_broken', menuItems: Throws })
  const BROKEN: InstanceView = {
    id: 'ds-g4', name: 'broken-crew', connection_method: 'ssh', ssm_target: '', ssh_host: 'ds-broken',
    aws_profile: '', aws_region: '', ssm_run_as: '', remote_port: 5476, local_port: 0, ttl: '20h',
    remote_bin: '', was_connected: false, provisioner_id: 'kept_g4_broken',
    status: { instance_id: 'ds-g4', state: 'disconnected' },
  } as InstanceView
  const noop = () => {}
  const rowProps = {
    inst: BROKEN, cloudTag: null, busy: '', deleting: false, confirmDelete: false, confirmRemove: false,
    connectBlocked: false, onConnect: noop, onOpen: noop, onDisconnect: noop, onSetEnabled: noop,
    onDiagnose: noop, onRemove: noop, onStop: noop, onStart: noop, onDelete: noop, onRequestDelete: noop,
    onRequestRemove: noop, onEdit: noop, onEditSaved: noop, editDraft: null, onEditDraftChange: noop,
    editExternallyChanged: [], editDraftSeq: 0, onEditRebase: noop, editing: false, blocked: false,
    signinJob: null, onRestartSignin: noop, restartingSignin: false, onFetchSignin: noop,
    fetchingSignin: false, signinNotice: null,
  }

  it('keeps the crashed row-actions notice in the menu offline', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => {})
    const u = userEvent.setup()
    renderWithProviders(<CrewRow {...rowProps} />, { store: createConnectedTestStore() })
    await u.click(screen.getByRole('button', { name: /details for broken-crew/i }))
    await u.click(screen.getByRole('button', { name: 'More actions for broken-crew' }))
    const failed = /The extra controls for broken-crew failed to load: edition bug/
    const menu = screen.getByRole('menu')
    expect(within(menu).getByText(failed)).toBeInTheDocument()
    goOffline()
    expect(within(screen.getByRole('menu')).getByText(failed)).toBeInTheDocument()
  })
})

// ── A tool call's output panel: a refused copy ──

describe('ToolCallPill', () => {
  it('keeps the refused copy notice offline', async () => {
    const message = { role: 'tool_result', content: 'zzq-one\nzzq-two' } as ChatMessage
    render(<ToolCallPill message={message} running={false} />)
    await userEvent.click(screen.getAllByRole('button')[0])
    await userEvent.click(screen.getByRole('button', { name: 'Copy' }))
    expect(await screen.findByTestId('tool-panel-copy-error')).toBeInTheDocument()
    goOffline()
    expect(screen.getByTestId('tool-panel-copy-error')).toBeInTheDocument()
  })
})

// ── The crash banner: the desktop app could not reveal the crash folder ──

describe('CrashReportNotice', () => {
  afterEach(() => { delete (window as unknown as { crashReportsAPI?: unknown }).crashReportsAPI })

  it('keeps the failed reveal notice offline', async () => {
    ;(window as unknown as { crashReportsAPI?: unknown }).crashReportsAPI = {
      get: vi.fn(async () => ({ newCount: 2 })),
      reveal: vi.fn(async () => ({ ok: false, error: 'log removed' })),
    }
    renderWithProviders(<CrashReportNotice />)
    fireEvent.click(await screen.findByRole('button', { name: /show diagnostics/i }))
    expect(await screen.findByTestId('crash-notice-reveal-error')).toBeInTheDocument()
    goOffline()
    expect(screen.getByTestId('crash-notice-reveal-error')).toBeInTheDocument()
  })
})

// ── Speech-to-Text microphone test: the browser found no microphone ──

describe('MicTestStrip', () => {
  let saved: PropertyDescriptor | undefined
  beforeEach(() => {
    saved = Object.getOwnPropertyDescriptor(navigator, 'mediaDevices')
    Object.defineProperty(navigator, 'mediaDevices', {
      configurable: true,
      value: { getUserMedia: vi.fn(() => Promise.reject(Object.assign(new Error('none'), { name: 'NotFoundError' }))) },
    })
  })
  afterEach(() => {
    if (saved) Object.defineProperty(navigator, 'mediaDevices', saved)
    else delete (navigator as unknown as { mediaDevices?: unknown }).mediaDevices
  })

  it('keeps the microphone error offline', async () => {
    const text = i18nT('hooks.mic.no_microphone_found_connect_one_or_pick_a_differ')
    render(<MicTestStrip deviceId="" />)
    fireEvent.click(screen.getByRole('button', { name: /test/i }))
    expect(await screen.findByText(text)).toBeInTheDocument()
    goOffline()
    expect(screen.getByText(text)).toBeInTheDocument()
  })
})

// ── The Tailscale direct link: a refused copy ──

describe('TailnetDirectLink', () => {
  it('keeps the refused copy notice offline', async () => {
    render(<TailnetDirectLink direct={{ state: 'active', urls: ['https://crew.example.ts.net/'] } as never} />)
    fireEvent.click(screen.getByRole('button', { name: 'Copy' }))
    expect(await screen.findByTestId('direct-link-copy-error')).toBeInTheDocument()
    goOffline()
    expect(screen.getByTestId('direct-link-copy-error')).toBeInTheDocument()
  })
})

// ── The Browser panel's native surface: the desktop annotate bridge failed ──

describe('WebPreviewPanelNativeSurface', () => {
  type Annotate = ReturnType<typeof useWebPreviewPanelAnnotate>
  type Native = ReturnType<typeof useNativeBrowser>

  // Driven through its own props, as WebPreviewPanel.nativeSurface.test.tsx
  // does: the error is what `useWebPreviewPanelAnnotate` hands it after a
  // failed `callAnnotate` on the desktop bridge.
  function Harness() {
    const [draft, setDraft] = useState('')
    const [annotateError, setAnnotateError] = useState('')
    const annotate = {
      canAnnotate: true, annotateOn: true, picking: false, editing: null, annotations: [], canSend: false,
      annotateBusy: false, annotateError, setAnnotateError, annotateErrorAskAgent: true, addedAck: false,
      clearArmed: false, noteInputRef: createRef<HTMLInputElement>(),
      toggleAnnotate: async () => { setAnnotateError('The page overlay did not answer.') },
      removeAnnotation: async () => {}, editAnnotation: () => {}, setEditingText: () => {},
      commitNote: () => {}, cancelNote: () => {}, clearAnnotations: () => {}, sendAnnotations: async () => {},
    } as unknown as Annotate
    const native = { state: { open: true, url: 'http://localhost:5173/' }, hostRef: () => {} } as unknown as Native
    return <WebPreviewPanelNativeSurface native={native} annotate={annotate} draft={draft} setDraft={setDraft}
      commitNative={() => {}} nativeInputRef={createRef<HTMLInputElement>()} />
  }

  it('keeps the annotate error offline', async () => {
    render(<Harness />)
    fireEvent.click(screen.getByTestId('browser-annotate'))
    expect(await screen.findByText('The page overlay did not answer.')).toBeInTheDocument()
    goOffline()
    expect(screen.getByText('The page overlay did not answer.')).toBeInTheDocument()
  })
})

// ── Library: the desktop shell refused to open a document in the editor ──

describe('SessionDocPath', () => {
  const PATH = '/ws/research/FINDINGS.md'
  const realFetch = globalThis.fetch
  beforeEach(() => { __resetPathKindCache() })
  afterEach(() => {
    delete (window as { fileOpenAPI?: unknown }).fileOpenAPI
    globalThis.fetch = realFetch
  })

  it('keeps the refused open-in-editor notice offline', async () => {
    ;(window as { fileOpenAPI?: unknown }).fileOpenAPI = { open: vi.fn(async () => ({ ok: false, error: 'no application to open .md' })) }
    stubPathKinds(() => 'file')
    render(<SessionDocPath path={PATH} />)
    fireEvent.click(await screen.findByRole('button', { name: `Open ${PATH} in editor` }, { timeout: 5000 }))
    expect(await screen.findByTestId('session-doc-editor-error', {}, { timeout: 5000 })).toBeInTheDocument()
    goOffline()
    expect(screen.getByTestId('session-doc-editor-error')).toBeInTheDocument()
  })
})

// ── A setting reference's command: a refused copy ──

describe('CopyCommandButton', () => {
  it('keeps the refused copy notice offline', async () => {
    const text = i18nT('components.runYourselfCard.copy_failed')
    render(<CopyCommandButton text="kirocrew config set x true" />)
    fireEvent.click(screen.getByRole('button'))
    expect(await screen.findByText(text)).toBeInTheDocument()
    goOffline()
    expect(screen.getByText(text)).toBeInTheDocument()
  })
})

// ── A user message: a refused copy ──

describe('UserMessage', () => {
  it('keeps the refused copy notice offline', async () => {
    const text = i18nT('pages.settings.remoteCrewPanel.copy_failed')
    render(<UserMessage content="copy me" renderContent={(c: string) => <span>{c}</span>} />)
    fireEvent.click(screen.getByTitle('Copy'))
    expect(await screen.findByText(text)).toBeInTheDocument()
    goOffline()
    expect(screen.getByText(text)).toBeInTheDocument()
  })
})

// ── Members > a Fargate crew: a refused copy of the task ARN ──

describe('FargateCrewView', () => {
  const ARN = 'arn:aws:ecs:us-west-2:123456789012:task/crew-cluster/0f1e2d3c4b5a69788796a5b4c3d2e1f0'
  const JOB = {
    id: 'jf', provider_id: 'aws_fargate', profile: 'dev', region: 'us-west-2', size_key: 'small', tag: 'kc-7a21cd',
    status: 'done', steps: [], instance_id: ARN, created_at: 1_758_460_000, updated_at: 1_758_460_000,
  } as LaunchJob
  const REPORT: LaunchTaskReport = {
    job_id: 'jf', task_arn: ARN, read_at: 1_758_470_400,
    task: {
      task_arn: ARN, cluster: 'crew-cluster', task_id: '0f1e2d3c4b5a69788796a5b4c3d2e1f0', last_status: 'RUNNING',
      desired_status: 'RUNNING', started_at: 1_758_460_000, stopped_at: null, stopped_reason: '',
    },
  }

  it('keeps the refused task ARN copy notice offline', async () => {
    vi.spyOn(api, 'cloudLaunchTask').mockResolvedValue(REPORT)
    renderWithProviders(<FargateCrewView job={JOB} open onClose={() => {}} goToSettings={() => {}} />)
    fireEvent.click(await screen.findByTestId('deploy-task-copy'))
    expect(await screen.findByTestId('deploy-task-copy-error')).toBeInTheDocument()
    goOffline()
    expect(screen.getByTestId('deploy-task-copy-error')).toBeInTheDocument()
  })
})

// ── Settings > About: the update switches' save failure ──

describe('About update switches', () => {
  afterEach(() => { delete (window as unknown as { updateAPI?: unknown }).updateAPI })

  it('keeps the desktop auto-download save notice offline', async () => {
    ;(window as unknown as { updateAPI?: unknown }).updateAPI = {
      getInfo: vi.fn(async () => ({ autoDownload: true })),
      setAutoDownload: vi.fn(async () => ({ ok: false })),
    }
    renderWithProviders(<AppAutoDownloadSwitch />)
    const toggle = await screen.findByRole('switch')
    await waitFor(() => expect(toggle).not.toHaveAttribute('aria-disabled', 'true'))
    fireEvent.click(toggle)
    expect(await screen.findByTestId('auto-download-save-error')).toBeInTheDocument()
    goOffline()
    expect(screen.getByTestId('auto-download-save-error')).toBeInTheDocument()
  })

  it('hides the gateway save notice of the same switch row offline', async () => {
    vi.spyOn(api, 'kirocrewConfig').mockResolvedValue({ dashboard: {} } as never)
    vi.spyOn(api, 'patchConfig').mockImplementation(async () => { throw gatewayFailure(500, 'Internal Server Error', '/api/config') })
    renderWithProviders(<UpdateRemindersSwitch />)
    const toggle = await screen.findByRole('switch')
    await waitFor(() => expect(toggle).not.toHaveAttribute('aria-disabled', 'true'))
    fireEvent.click(toggle)
    expect(await screen.findByTestId('update-reminders-save-error')).toBeInTheDocument()
    goOffline()
    expect(screen.queryByTestId('update-reminders-save-error')).toBeNull()
  })
})

// ── Settings > People > Connection sources: a refused copy of the Crew link ──

describe('PeopleSources', () => {
  it("keeps a teammate's refused link copy notice offline", async () => {
    vi.spyOn(api, 'tailscaleInvites').mockResolvedValue(null as never)
    vi.spyOn(api, 'sharedCrewSsm').mockResolvedValue(null as never)
    const direct = {
      state: 'active', reason: '', method: 'localapi_unix', owner_login: 'owner@example.test',
      urls: ['http://100.64.0.1:5476/'], addresses: ['100.64.0.1'],
    }
    renderWithProviders(
      <PeopleSources
        sources={[{ id: 'tailscale', state: 'available', reason: '', people: 1 }]}
        capabilities={{ tailnet_direct: direct } as never}
        mode={null}
        teammate
      />,
    )
    fireEvent.click(screen.getByTestId('share-hero-copy'))
    expect(await screen.findByTestId('share-hero-copy-error')).toBeInTheDocument()
    goOffline()
    expect(screen.getByTestId('share-hero-copy-error')).toBeInTheDocument()
  })
})

// ── Code view: the Web Worker pool that highlights it failed ──

describe('PierreCodeImpl', () => {
  // A fresh module graph that sees a Worker API, so the code view asks for the
  // (failed) pool; its ErrorNotice reads that graph's own outage state.
  let Impl: typeof import('../pierre/PierreImpl')
  let report: typeof import('../utils/errorReport')
  let freshBand: () => void
  beforeEach(async () => {
    vi.resetModules()
    // Undone by hand below: a file-wide `vi.unstubAllGlobals()` would also undo
    // the globals integration/setup.ts stubs.
    ;(globalThis as { Worker?: unknown }).Worker = class {}
    Impl = await import('../pierre/PierreImpl')
    report = await import('../utils/errorReport')
    report.__resetGatewayConnectedForTests()
    freshBand = report.registerOfflineBand()
  })
  afterEach(() => {
    cleanup()
    freshBand()
    report.__resetGatewayConnectedForTests()
    delete (globalThis as { Worker?: unknown }).Worker
  })

  it('keeps the highlighting-unavailable notice offline: the Web Worker failed, no gateway call', () => {
    render(<Impl.PierreCodeImpl file={{ name: 'a.ts', contents: 'const a = 1\n' }} />)
    expect(screen.getByRole('alert')).toHaveTextContent('worker script failed to load')
    act(() => { report.setGatewayConnected(false) })
    expect(screen.getByRole('alert')).toHaveTextContent('worker script failed to load')
  })
})
