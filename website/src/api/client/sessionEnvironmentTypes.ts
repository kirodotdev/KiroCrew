/** Session environment profiles and the remote workspace replies the dashboard reads.
 *  Served through `api/client.ts`, the import path callers use. */

export interface SessionEnvironmentProfile {
  id: string
  name: string
  provider: string
  workdir: string
  /** Template name, what tells two profiles apart; older gateways omit it. */
  template?: string
  /** Connected computers only (`provider: 'connected_computer'`): its connector is live now. */
  connected?: boolean
  /** Connected computers only: another computer has the same name, so show its id (B09). */
  label_is_shared?: boolean
}

export interface RemoteDirListing {
  root: string
  path: string
  entries: { name: string; dir: boolean }[]
  truncated: boolean
}

export interface RemoteFileContent {
  root: string
  path: string
  content: string
  binary: boolean
  truncated: boolean
}

export interface RemoteEnvironmentHealth {
  state: 'running' | 'stopped' | 'unavailable' | 'not_created'
  workspace?: string
  workdir?: string
  error?: string
  stats?: {
    arch: string
    cpus: number
    load?: number[]
    memory?: { total_bytes: number; available_bytes: number }
    disk?: { total_bytes: number; free_bytes: number }
    uptime_s?: number
  }
}

export interface RemoteGitResult {
  root: string
  /** False for a non-repository, or a failure accompanied by error_text. */
  git: boolean
  output?: string
  code?: 'git_failed'
  /** Subprocess failure only; a non-repository or unborn branch is not an error. */
  error_text?: string
  truncated?: boolean
}
