/** What a chat's session environment endpoints answer. Import these from `api/client`. */
import type { RunnerAvailability } from './client/instances'

export interface SessionEnvironmentProfile {
  id: string
  name: string
  provider: string
  workdir: string
  /** Template name, what tells two profiles apart; older gateways omit it. */
  template?: string
  /** A connected server's runner pool (provider `connected_server_pool`): the
   *  server's name, its runners free now, and the kinds of machine in it. */
  server?: string
  free?: number | null
  machines?: string
  /** A connected server's shared folder (provider `connected_server_folder`): the
   *  pool its chats run on. */
  pool_name?: string | null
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

/** `withheld`: the 'strict' agent sandbox lends no gateway login to remote sessions.
 *  `unsupported`: a Windows gateway lends no git login to remote sessions yet. */
export type GitLoginStatus = 'signed_in' | 'not_signed_in' | 'unchecked' | 'withheld' | 'unsupported'

export interface SessionEnvironmentsCheck {
  coder: { ok: boolean; owner?: string; error?: string }
  profiles: { id: string; ok: boolean; error?: string }[]
  /** Per saved Sprites profile: API token saved and accepted. Older gateways omit it. */
  sprites?: { id: string; ok: boolean; error?: string }[]
  /** Per saved boxd profile: CLI installed and signed in. Older gateways omit it. */
  boxd?: { id: string; ok: boolean; error?: string }[]
  /** Absent from a gateway that predates the git rows. */
  git?: Record<string, GitLoginStatus>
}

export interface SessionEnvironmentWorkspace {
  workspace: string
  /** Older gateways omit it; those rows are Coder workspaces. */
  provider?: 'coder' | 'sprites' | 'boxd'
  slot: string
  /** The profile the chat is bound to; empty when unknown. */
  profile?: string
  state: string
  template: string
  created_at: string
  /** Set once the owning session is archived: when the workspace is deleted. */
  deletion_due_at: string
}

/** Provider-neutral stages of a remote session's start, in order. */
export type SessionEnvironmentStartStage = 'checking' | 'waiting_for_runner' | 'provisioning' | 'connecting' | 'starting_agent'

export interface SlotEnvironment {
  /** Recorded placement survives a profile being removed or reused. */
  provider?: string | null
  profile: string | null
  /** What to call the bound choice, even when `profiles` no longer lists it. */
  profile_name?: string | null
  /** A chat on a connected server's runner: the pool, runner ('' until one is known) and
   *  server in use. */
  runs_on?: { pool: string; runner: string; server: string } | null
  /** A pick that takes over with the chat's next message (`profile` null is this machine). */
  next?: { profile: string | null; name?: string | null } | null
  profiles: SessionEnvironmentProfile[]
  /** True once the session has a message: its environment can no longer change. */
  locked?: boolean
  /** A runtime in this gateway is attached to the remote workspace. */
  attached?: boolean
  /** Set while this session's environment is starting in THIS gateway. */
  starting?: {
    stage: SessionEnvironmentStartStage
    stage_elapsed_s: number
    elapsed_s: number
    /** Every stage this start has entered, in order. Older gateways omit it. */
    entered?: SessionEnvironmentStartStage[]
    /** The gateway already had this session attached: an engine restart. */
    reconnect?: boolean
    /** While waiting for a server runner: what the wait is on. */
    availability?: RunnerAvailability
  } | null
}
