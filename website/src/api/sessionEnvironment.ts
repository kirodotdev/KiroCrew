/** The environment a chat's session runs in (`/api/session-environments`, `/api/chat/slots/{slot}/environment`). */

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
export type SessionEnvironmentStartStage = 'checking' | 'provisioning' | 'connecting' | 'starting_agent'

export interface SlotEnvironment {
  /** Recorded placement survives a profile being removed or reused. */
  provider?: string | null
  profile: string | null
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
  } | null
}
