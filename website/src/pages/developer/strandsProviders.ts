/**
 * The Strands harness's model providers, as Settings > Agent Harness offers them.
 *
 * The provider ids and every environment-variable name below are the Strands
 * CLI's own (`@strands-agents/cli`, `tui/view/setup-wizard/providers.js` and
 * `tui/provider/environment.js`). The gateway accepts only those names under
 * `agent.strands_env`, so a name spelled here that the CLI does not read is a
 * value the session would refuse at start.
 *
 * Every value is stored in the Secrets vault and only its `secret://` reference
 * is written to `agent.strands_env`: the config refuses a literal value there, a
 * region or a URL included, so the non-credential settings take the same path as
 * the keys and are equally write-only once saved.
 */

import { readAgentEnvMap } from './agentEnvMap'

/** The config path the card writes the reference map to. */
export const STRANDS_ENV_KEY = 'agent.strands_env'

/** One value the provider reads from its environment. */
export interface StrandsProviderField {
  /** The environment-variable name the Strands CLI reads. */
  env: string
  /** A credential (masked while typed) rather than a plain setting such as a region. */
  secret: boolean
  /** Whether the provider works without it. */
  optional: boolean
}

/** One Strands model provider. `id` is the CLI's own provider id. */
export interface StrandsProvider {
  id: 'bedrock' | 'bedrock-mantle' | 'anthropic' | 'openai' | 'google' | 'ollama' | 'litellm'
  /** Whether the provider signs in through the AWS credential chain when no field is set. */
  awsChain: boolean
  fields: readonly StrandsProviderField[]
}

// A Bedrock API key and its region. No profile field: the agent's sandbox hides
// the host's AWS config and SSO files from the Strands child, so a profile name
// cannot resolve there.
const AWS_FIELDS: readonly StrandsProviderField[] = [
  { env: 'AWS_BEARER_TOKEN_BEDROCK', secret: true, optional: false },
  { env: 'AWS_REGION', secret: false, optional: false },
]

/** In the CLI's own order, which is also the order the picker lists them in. */
export const STRANDS_PROVIDERS: readonly StrandsProvider[] = [
  { id: 'bedrock', awsChain: true, fields: AWS_FIELDS },
  { id: 'bedrock-mantle', awsChain: true, fields: AWS_FIELDS },
  { id: 'anthropic', awsChain: false, fields: [{ env: 'ANTHROPIC_API_KEY', secret: true, optional: false }] },
  { id: 'openai', awsChain: false, fields: [{ env: 'OPENAI_API_KEY', secret: true, optional: false }] },
  { id: 'google', awsChain: false, fields: [{ env: 'GEMINI_API_KEY', secret: true, optional: false }] },
  { id: 'ollama', awsChain: false, fields: [{ env: 'OLLAMA_HOST', secret: false, optional: true }] },
  {
    id: 'litellm',
    awsChain: false,
    fields: [
      { env: 'LITELLM_BASE_URL', secret: false, optional: false },
      { env: 'LITELLM_API_KEY', secret: true, optional: true },
    ],
  },
]

/** The provider a fresh install starts on: the CLI's own default. */
export const DEFAULT_STRANDS_PROVIDER = STRANDS_PROVIDERS[0]

/** The vault entry this card stores *env* under. One fixed name per variable, so
 *  saving again replaces the value rather than leaving the old one behind. */
export function strandsVaultName(env: string): string {
  return `STRANDS_${env}`
}

/** `agent.strands_env` as a plain string map; anything else reads as empty. */
export function readStrandsEnv(cfg: unknown): Record<string, string> {
  return readAgentEnvMap(cfg, 'strands_env')
}

/** The config path the provider picker writes. */
export const STRANDS_PROVIDER_KEY = 'agent.strands_provider'

/** The config path the model field writes. */
export const STRANDS_MODEL_KEY = 'agent.strands_model'

/** The model value that names no model: the backend passes no `--model`, and the
 *  provider's own default runs. The setting's default. */
export const STRANDS_MODEL_AUTO = 'auto'

/** `agent.strands_provider` as a provider: empty, unset or unknown reads as Bedrock. */
export function readStrandsProvider(cfg: unknown): StrandsProvider {
  const agent = (cfg as { agent?: unknown } | undefined)?.agent
  const raw = (agent as { strands_provider?: unknown } | undefined)?.strands_provider
  const id = typeof raw === 'string' ? raw.trim().toLowerCase() : ''
  return STRANDS_PROVIDERS.find(p => p.id === id) ?? DEFAULT_STRANDS_PROVIDER
}

/** `agent.strands_model` as the field shows it: empty for `auto` or unset. */
export function readStrandsModel(cfg: unknown): string {
  const agent = (cfg as { agent?: unknown } | undefined)?.agent
  const raw = (agent as { strands_model?: unknown } | undefined)?.strands_model
  const model = typeof raw === 'string' ? raw.trim() : ''
  return model === STRANDS_MODEL_AUTO ? '' : model
}

/** The config path of the user's own provider list (`agent.strands_providers`). */
export const STRANDS_PROVIDERS_KEY = 'agent.strands_providers'

/** The most models one entry holds; Save refuses more (`_MAX_MODELS` in `config/strands_providers.py`). */
export const STRANDS_MAX_MODELS = 50

/** How a list entry talks to its vendor. The first three carry a base URL; the
 *  last three are the built-in prefixes, so OpenAI, Anthropic, Bedrock and Gemini
 *  can be entries too. */
export type StrandsWire = 'openai-responses' | 'openai-chat' | 'anthropic' | 'bedrock' | 'bedrock-mantle' | 'google'

export const STRANDS_WIRES: readonly StrandsWire[] = [
  'openai-responses', 'openai-chat', 'anthropic', 'bedrock', 'bedrock-mantle', 'google',
]

/** One entry of `agent.strands_providers`, in the config's own spelling. */
export interface StrandsProviderEntry {
  /** Slug; a chat picks `<id>/<model>`. */
  id: string
  /** The preset it was made from, or `custom`. */
  preset: string
  wire: StrandsWire
  /** Empty for the wires that take none. */
  base_url: string
  /** `secret://<name>`, or empty (a loopback server with no key). */
  key: string
  models: string[]
  /** Only for the two Bedrock wires. */
  region: string
  /** Extra request headers, name to `secret://<name>`; only on the base-URL wires. */
  headers: Record<string, string>
}

/** The most extra headers one entry may send. */
export const STRANDS_MAX_HEADERS = 8

// The gateway's rule (`config/strands_providers.py`); this only answers before the round trip.
const HEADER_NAME_RE = /^[A-Za-z0-9][A-Za-z0-9-]{0,63}$/
const RESERVED_HEADER_NAMES = new Set([
  'authorization', 'proxy-authorization', 'x-api-key', 'api-key', 'cookie', 'host',
  'content-type', 'content-length', 'transfer-encoding', 'connection', 'keep-alive',
  'te', 'trailer', 'upgrade',
])
const RESERVED_HEADER_PREFIXES = ['anthropic-', 'openai-', 'x-stainless-', 'proxy-', 'sec-']

/** Why *name* cannot be one of an entry's extra headers, or null. *others* are the
 *  entry's other header names. */
export function strandsHeaderNameProblem(name: string, others: readonly string[]): 'format' | 'reserved' | 'taken' | null {
  if (!HEADER_NAME_RE.test(name)) return 'format'
  const lowered = name.toLowerCase()
  if (RESERVED_HEADER_NAMES.has(lowered) || RESERVED_HEADER_PREFIXES.some(p => lowered.startsWith(p))) return 'reserved'
  if (others.some(o => o.toLowerCase() === lowered)) return 'taken'
  return null
}

/** Whether *value* can be sent as a header: one line of printable ASCII, up to 4096
 *  characters, with no space at either end. The gateway checks the same rule. */
export function strandsHeaderValueOk(value: string): boolean {
  return /^[\x21-\x7e](?:[\x20-\x7e]{0,4094}[\x21-\x7e])?$/.test(value)
}

/** The vault entry a new header value for entry *id* goes under: the first
 *  `STRANDS_P_<id>_HEADER_<n>` the vault does not hold (*taken*), so a save never
 *  overwrites a value something still reads. */
export function strandsHeaderVaultName(id: string, taken: readonly string[]): string {
  for (let n = 1; ; n++) {
    const name = ['STRANDS_P', id, 'HEADER', String(n)].join('_')
    if (!taken.includes(name)) return name
  }
}

/** Whether *wire* sends to a base URL the user names. */
export function wireTakesBaseUrl(wire: StrandsWire): boolean {
  return wire === 'openai-responses' || wire === 'openai-chat' || wire === 'anthropic'
}

/** Whether *wire* needs a region. */
export function wireNeedsRegion(wire: StrandsWire): boolean {
  return wire === 'bedrock' || wire === 'bedrock-mantle'
}

function text(v: unknown): string {
  return typeof v === 'string' ? v.trim() : ''
}

function readHeaders(v: unknown): Record<string, string> {
  if (!v || typeof v !== 'object' || Array.isArray(v)) return {}
  const out: Record<string, string> = {}
  for (const [name, ref] of Object.entries(v as Record<string, unknown>)) {
    if (name.trim()) out[name.trim()] = text(ref)
  }
  return out
}

/** `agent.strands_providers` as entries; a malformed row is skipped. */
export function readStrandsProviderEntries(cfg: unknown): StrandsProviderEntry[] {
  const agent = (cfg as { agent?: unknown } | undefined)?.agent
  const raw = (agent as { strands_providers?: unknown } | undefined)?.strands_providers
  if (!Array.isArray(raw)) return []
  const out: StrandsProviderEntry[] = []
  for (const row of raw) {
    if (!row || typeof row !== 'object') continue
    const r = row as Record<string, unknown>
    const id = text(r.id)
    const wire = text(r.wire) as StrandsWire
    if (!id || !STRANDS_WIRES.includes(wire)) continue
    out.push({
      id,
      preset: text(r.preset),
      wire,
      base_url: text(r.base_url),
      key: text(r.key),
      models: Array.isArray(r.models) ? r.models.map(text).filter(Boolean) : [],
      region: text(r.region),
      headers: readHeaders(r.headers),
    })
  }
  return out
}

/** The vault entry a new key for entry *id* goes under: the first of
 *  `STRANDS_P_<id>_KEY`, `..._KEY_2`, `..._KEY_3`, ... that the vault does not hold
 *  (*taken*). A save never overwrites a vault entry, so neither the key the entry
 *  names now nor one another setting still reads can be lost to a refused save. */
export function strandsEntryVaultName(id: string, taken: readonly string[] = []): string {
  const first = ['STRANDS_P', id, 'KEY'].join('_')
  if (!taken.includes(first)) return first
  for (let n = 2; ; n++) {
    const name = `${first}_${n}`
    if (!taken.includes(name)) return name
  }
}

/** Why *id* cannot name a new entry, or null. The gateway checks the same rules;
 *  this only answers before the round trip. */
export function strandsEntryIdProblem(id: string, taken: readonly string[]): 'format' | 'builtin' | 'taken' | null {
  if (!/^[a-z0-9][a-z0-9-]{0,31}$/.test(id)) return 'format'
  if (STRANDS_PROVIDERS.some(p => p.id === id)) return 'builtin'
  if (taken.includes(id)) return 'taken'
  return null
}

/**
 * Whether new sessions need a model named for *provider*. With `auto` the backend
 * passes no `--model`, and the project then runs its own default, a Bedrock model,
 * whatever provider is picked. So every provider but Bedrock needs a model id.
 */
export function strandsModelRequired(provider: StrandsProvider): boolean {
  return provider.id !== DEFAULT_STRANDS_PROVIDER.id
}
