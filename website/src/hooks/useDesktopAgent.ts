/**
 * The desktop agent's reads for the dashboard: the app's bridge
 * (`window.desktopAgentAPI`, the macOS desktop app that spawned its own gateway),
 * its shortcut config and microphone reading, and the gateway's State. Each read
 * runs only where the bridge exists, so a plain browser asks nothing.
 */
import { useCallback, useState } from 'react'
import { useQuery, useQueryClient, type QueryClient } from '@tanstack/react-query'
import { api } from '../api/client'
import type { DesktopAgentState } from '../api/client/browserAndComputerUse'
import { DESKTOP_AGENT_CONFIG_QUERY_KEY, DESKTOP_AGENT_STATE_QUERY_KEY, readDesktopAgentState } from '../api/desktopAgentStateQuery'
import { announceShortcutRecording, useCancelWhenAnotherRecorderStarts } from './useExclusiveShortcutRecording'
import { useAcceleratorCapture } from './useGlobalHotkey'
import { usePreviewFlag } from './usePreviewFlag'
import { PREVIEW_ASK_KIRO_CREW } from '../utils/previewFlags'

export const DESKTOP_AGENT_MIC_QUERY_KEY = ['desktop-agent-mic'] as const

/** The bridge, or undefined outside the desktop app that runs this gateway. */
export function desktopAgentBridge(): DesktopAgentAPI | undefined {
  return typeof window === 'undefined' ? undefined : window.desktopAgentAPI
}

/** The app's shortcut config, or null while unread and where there is no bridge. */
export function useDesktopAgentConfig(): DesktopAgentConfig | null {
  const bridge = desktopAgentBridge()
  const { data } = useQuery({
    queryKey: DESKTOP_AGENT_CONFIG_QUERY_KEY,
    // `enabled` holds the query back without the bridge.
    queryFn: () => bridge!.getConfig(),
    enabled: !!bridge,
    // Read again by each page that asks: the app may have changed its answer by itself.
    staleTime: 0,
    retry: false,
  })
  return bridge && data ? data : null
}

/** True when this window may show the desktop agent's setup: its feature preview is
 *  on, the bridge exists and the app spawned the gateway it loads. */
export function useDesktopAgentOffered(): boolean {
  const preview = usePreviewFlag(PREVIEW_ASK_KIRO_CREW)
  return useDesktopAgentConfig()?.offered === true && preview
}

/** Whether Ask Kiro Crew can run here: true in the Mac desktop app on the gateway it
 *  spawned, null while that app has not answered yet. */
export function useDesktopAgentWorksHere(): boolean | null {
  const config = useDesktopAgentConfig()
  if (desktopAgentBridge() === undefined) return false
  return config === null ? null : (config.owned ?? config.offered)
}

/** Have the app read the feature preview again, which it does on each config read,
 *  and keep its answer. Each call asks, so the last one follows the last change. */
export function rereadDesktopAgentConfig(queryClient: QueryClient): void {
  desktopAgentBridge()?.getConfig().then(
    config => { queryClient.setQueryData(DESKTOP_AGENT_CONFIG_QUERY_KEY, config) },
    () => {},
  )
}

/** macOS's microphone reading for the app. Never prompts; `unknown` when unread. */
export function useDesktopAgentMicStatus(enabled = true): { status: DesktopAgentMicStatus; refresh: () => Promise<unknown> } {
  const bridge = desktopAgentBridge()
  const q = useQuery({
    queryKey: DESKTOP_AGENT_MIC_QUERY_KEY,
    queryFn: () => bridge!.getMicStatus(),
    enabled: !!bridge && enabled,
    retry: false,
  })
  return { status: q.data ?? 'unknown', refresh: q.refetch }
}

async function readState(): Promise<DesktopAgentState> {
  const state = readDesktopAgentState(await api.getDesktopAgentState())
  if (!state) throw new Error('desktop agent state unreadable')
  return state
}

/** Reads of the State a failed first read gets again before it shows its error:
 *  the panel window loads with the app, possibly before its gateway answers. */
export const DESKTOP_AGENT_STATE_READ_RETRIES = 2

/** The gateway's desktop agent State: read once, then kept current by the
 *  `data` of the `desktop_agent_state` frames the owner's socket receives, and
 *  read again after the socket reconnects (`refreshServerStateAfterReconnect`). */
/** *failed*: the last read, so a *state* still held then is an older one. */
export function useDesktopAgentState(enabled = true): { state: DesktopAgentState | null; failed: boolean; refetch: () => Promise<{ data?: DesktopAgentState; isError: boolean }> } {
  const bridge = desktopAgentBridge()
  const q = useQuery({
    queryKey: DESKTOP_AGENT_STATE_QUERY_KEY,
    queryFn: readState,
    enabled: !!bridge && enabled,
    staleTime: Infinity,
    retry: DESKTOP_AGENT_STATE_READ_RETRIES,
  })
  return { state: q.data ?? null, failed: q.isError, refetch: q.refetch }
}

/** Short text for each refusal `setConfig` answers with. Literal keys so the
 *  i18n key checker resolves them. */
export const SHORTCUT_ERROR_KEY: Record<Exclude<DesktopAgentConfigError, ''>, string> = {
  reserved: 'desktopAgent.shortcut.error_reserved',
  unavailable: 'desktopAgent.shortcut.error_unavailable',
  invalid: 'desktopAgent.shortcut.error_invalid',
}

export interface DesktopAgentShortcutRecorder {
  recording: boolean
  saving: boolean
  /** The last refusal, or '' (a failed call reads as `unavailable`). */
  error: DesktopAgentConfigError
  startRecording: () => void
  cancelRecording: () => void
  /** Bind *accelerator* and turn the desktop agent's shortcut on. */
  save: (accelerator: string) => void
  /** Turn the shortcut off; the app keeps the chord for next time. */
  turnOff: () => void
}

/**
 * Editor state for the desktop agent's shortcut, the same capture the summon
 * hotkey records with ({@link useAcceleratorCapture}). The app answers every
 * change with ok or a refusal code; after either, the config is read again so
 * the row shows what the app holds.
 */
export function useDesktopAgentShortcutRecorder(): DesktopAgentShortcutRecorder {
  const queryClient = useQueryClient()
  const [recording, setRecording] = useState(false)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<DesktopAgentConfigError>('')

  const write = useCallback((cfg: { enabled?: boolean; hotkey?: string }) => {
    const bridge = desktopAgentBridge()
    setRecording(false)
    if (!bridge) return
    setSaving(true)
    setError('')
    bridge.setConfig(cfg).then(
      answer => setError(answer.ok ? '' : answer.error || 'unavailable'),
      () => setError('unavailable'),
    ).finally(() => {
      setSaving(false)
      void queryClient.invalidateQueries({ queryKey: DESKTOP_AGENT_CONFIG_QUERY_KEY })
    })
  }, [queryClient])

  const save = useCallback((accelerator: string) => write({ hotkey: accelerator, enabled: true }), [write])
  const turnOff = useCallback(() => write({ enabled: false }), [write])
  const startRecording = useCallback(() => {
    announceShortcutRecording()
    setRecording(true)
  }, [])
  const cancelRecording = useCallback(() => setRecording(false), [])
  useCancelWhenAnotherRecorderStarts(recording, cancelRecording)
  useAcceleratorCapture(recording, save, cancelRecording)

  return { recording, saving, error, startRecording, cancelRecording, save, turnOff }
}
