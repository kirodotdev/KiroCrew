/**
 * The secrets a Kiro Crew Server keeps for one person: their shape on
 * the wire (`kirocrew_server/member_secrets.py`), each kind's fields, and what a
 * form sends. No value ever comes back: a secret field answers a hint only.
 */
export type SecretKind = 'github' | 'aws' | 'env' | 'file'

export interface ServerSecret {
  id: string
  name: string
  kind: SecretKind
  /** Whether chats on runners get it. */
  mount: boolean
  /** The fields that are not secret, as saved. */
  fields: Record<string, string>
  /** Each saved secret field, with its last characters when they can be shown. */
  hints: Record<string, string | null>
  /** Where a chat finds it (`GH_TOKEN`, `AWS profile default`, `~/.npmrc`). */
  available_as: string[]
  created_at: number
  updated_at: number
}

export interface SecretChange { name?: string; fields?: Record<string, string>; mount?: boolean }
export interface NewSecret { name: string; kind: SecretKind; fields: Record<string, string> }

/** The calls a surface makes: the portal to its own server, the app through its gateway. */
export interface ServerSecretsApi {
  list: () => Promise<ServerSecret[]>
  create: (secret: NewSecret) => Promise<ServerSecret>
  update: (id: string, change: SecretChange) => Promise<ServerSecret>
  remove: (id: string) => Promise<unknown>
}

export interface FieldSpec {
  name: string
  required?: boolean
  secret?: boolean
  multiline?: boolean
  placeholder?: string
  maxLength?: number
}

/** The kinds in the order the form offers them, as `secret_kinds.KINDS` has them. */
export const SECRET_FIELDS: Record<SecretKind, readonly FieldSpec[]> = {
  github: [
    { name: 'token', required: true, secret: true },
    { name: 'git_name' },
    { name: 'git_email' },
    { name: 'host', placeholder: 'github.com' },
  ],
  aws: [
    { name: 'access_key_id', required: true },
    { name: 'secret_access_key', required: true, secret: true },
    { name: 'session_token', secret: true },
    { name: 'region', placeholder: 'us-east-1' },
    { name: 'profile', placeholder: 'default' },
  ],
  env: [
    { name: 'variable', required: true, placeholder: 'NPM_TOKEN' },
    { name: 'value', required: true, secret: true },
  ],
  file: [
    { name: 'path', required: true, placeholder: '~/.kube/config' },
    { name: 'content', required: true, secret: true, multiline: true, maxLength: 12000 },
  ],
}
export const SECRET_KINDS = Object.keys(SECRET_FIELDS) as SecretKind[]

/** The name a new secret takes when the person types none. */
export function defaultName(kind: SecretKind, values: Record<string, string>): string {
  const typed = (field: string) => (values[field] ?? '').trim()
  if (kind === 'github') return typed('host') || 'GitHub'
  if (kind === 'aws') return `AWS ${typed('profile') || 'default'}`
  return typed(kind === 'env' ? 'variable' : 'path').slice(-64)
}

/** Whether every required field has a value, typed now or already saved. */
export function complete(kind: SecretKind, values: Record<string, string>, saved?: ServerSecret): boolean {
  return SECRET_FIELDS[kind].every(f =>
    !f.required || (values[f.name] ?? '').trim() !== '' || (!!f.secret && !!saved && f.name in saved.hints))
}

/**
 * The fields a form sends. A new secret sends what was typed. A saved one sends
 * what changed: an emptied plain field clears it, an empty secret field keeps it.
 * New AWS keys also replace the session token, which belongs to the old ones.
 */
export function fieldsToSend(kind: SecretKind, values: Record<string, string>, saved?: ServerSecret): Record<string, string> {
  const out: Record<string, string> = {}
  for (const f of SECRET_FIELDS[kind]) {
    const value = values[f.name] ?? ''
    if (value.trim() !== '' ? value !== saved?.fields[f.name] : !!saved && f.name in saved.fields) out[f.name] = value
  }
  if (saved && kind === 'aws' && 'session_token' in saved.hints && ('access_key_id' in out || 'secret_access_key' in out)) {
    out.session_token = values.session_token ?? ''
  }
  return out
}
