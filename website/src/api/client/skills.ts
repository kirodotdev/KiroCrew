/**
 * Prompts and skills: prompt (Agent SOP) CRUD, the skill list, project
 * trust, skill detail/tree/file and CRUD, the pending auto-skill queue, pin and
 * inject-on-trigger, a learned skill's saved versions and their restore, the
 * context budget, and skill discovery, preview and install.
 */

import { withDeadline } from '../../lib/withDeadline'
import { asFrontRead } from '../readGate'
import type { ClientTransport } from './transport'

/** Deadline for `api.skills`. Measured on one host inside twenty minutes: 0.62s
 *  healthy, then 9.76s, 41.41s, 168.71s for a byte-identical payload. 15s clears
 *  the 9.76s case that still completed and cuts off the pathological ones.
 *  Rationale in the CR description. */
export const SKILLS_TIMEOUT_MS = 15_000

/** Static-validation verdict for a pending auto-skill candidate's bundled
 *  scripts, served on both the pending list entries and the detail payload
 *  (`/api/skills/-/pending[/{slug}]`). `ok: true` with an empty report when the
 *  candidate has no scripts; on failure `report` maps each offending file to
 *  its flagged constructs. The same report rides the 422
 *  `script_validation_failed` approve refusal. */
export interface SkillScriptValidation {
  ok: boolean
  report: Record<string, string[]>
}

/** One installed folder as `GET /api/agent-plugins` reports it. `state` is the
 *  loader's verdict; `reason` explains `invalid` and `not-a-plugin` in the
 *  loader's own English; `legacy_power` marks a `POWER.md` Power. `failed`, on
 *  the record for its `reason` and on an issue for its `message`, marks a read
 *  that failed on this host (a permission error, say) rather than a rule the
 *  plugin's files break. A `plugin` issue repeats an invalid record's `reason`.
 *  `loaded` is false for every record: Kiro Crew lists plugins and loads none. */
export interface AgentPluginRecord {
  name: string
  state: 'invalid' | 'not-a-plugin' | 'off'
  reason: string | null
  failed: boolean
  legacy_power: boolean
  loaded: boolean
  version: string | null
  /** The 1.1.0 `displayName`, or null when there is none to show. */
  display_name: string | null
  description: string | null
  servers: { name: string; type: string; command?: string; url?: string }[]
  skills: { name: string; description: string }[]
  issues: { component: string; entry: string | null; message: string; failed: boolean }[]
}

/** `index_error` says why `installed.json` could not be read. The list is then
 *  empty because nothing could be listed, not because nothing is installed. */
export interface AgentPluginsResponse {
  plugins: AgentPluginRecord[]
  index_error: string | null
}

/** `GET /api/skills/{name}/-/versions`: a learned (`auto/`) skill's saved
 *  versions, newest first. `saved_at` is when that text stopped being live. */
export interface SkillVersionsResponse {
  current_version: number
  versions: { version: number; saved_at: string }[]
}

/** `GET /api/skills/{name}/-/versions/{version}`: `diff` runs from the live text
 *  to what a restore of this version writes, both redacted. `base_hash` is the
 *  live file's sha256 and `restored_hash` the sha256 of the text a restore
 *  writes: `restoreSkillVersion` sends both back. `live` is true when this
 *  version's text is the live text already. */
export interface SkillVersionDetail {
  diff: string
  base_hash: string
  restored_hash: string
  live: boolean
  /** The skill has a `scripts/` folder, which a restore leaves as it is. */
  has_scripts: boolean
}

export function createSkillsEndpoints({ get, post, put, del, j, jfetch: fetch }: ClientTransport) {
  const library = {
    // Prompts (Agent SOPs)
    prompts: () => fetch('/api/prompts').then(j),
    promptDetail: (name: string, scope?: 'global' | 'local') =>
      fetch('/api/prompts/' + name.split('/').map(encodeURIComponent).join('/')
        + (scope ? '?scope=' + scope : '')).then(j),
    createPrompt: (name: string, content: string, scope: 'global' | 'local') =>
      post('/api/prompts', { name, content, scope }).then(j),
    updatePrompt: (name: string, scope: 'global' | 'local', content: string, baseHash: string) =>
      put('/api/prompts/' + encodeURIComponent(name) + '?scope=' + scope, { content, base_hash: baseHash }).then(j),
    deletePrompt: (name: string, scope: 'global' | 'local') =>
      del('/api/prompts/' + encodeURIComponent(name) + '?scope=' + scope).then(j),
    // Skills
    // sessionKey names the REAL chat slot so the server can resolve THIS chat's
    // project and include its `<project>/.kiro/skills`. Without it the shared
    // `dashboard:ui` placeholder makes the server fall back to "the one project
    // every slot shares", so workspace skills leak between chats on different
    // projects and vanish entirely when two chats disagree (#2457, #3551).
    // agent, when given, scopes the listing to that agent's own skill:// mapping;
    // an agent with no explicit mapping keeps the unfiltered listing. When the
    // mapping IS applied the server answers with the envelope
    // {skills, agent_scoped: true, agent} instead of the bare array, so the
    // picker can cue the scope (and tell "nothing mapped" from "nothing exists").
    // Consume through lib/skillsPayload.ts unwrapSkills() rather than assuming an array.
    // Bounded HERE, not per initiator: react-query dedupes on the key, so the
    // weakest initiator would otherwise decide whether the promise is bounded.
    // Ahead of the background re-reads at the read gate: the `$` menu and the Skills lists wait on it.
    skills: (sessionKey?: string, agent?: string, signal?: AbortSignal) =>
      asFrontRead(() => withDeadline(SKILLS_TIMEOUT_MS, signal, s =>
        get('/api/skills' + (agent ? '?agent=' + encodeURIComponent(agent) : ''),
            sessionKey, s).then(j))),
    /** Project-skills trust: this chat's grant state plus every stored grant. */
    skillTrust: (sessionKey?: string) => get('/api/skills/-/trust', sessionKey).then(j),
    /** Grant trust to THIS chat's project. The server takes the directory from
     *  the slot, not from us — a caller-supplied path would let any caller
     *  consent for a directory the operator never opened. */
    // expectedKey is the canonical identity returned by the consent snapshot. It
    // is a confirmation, not a selector: the server still derives the directory
    // from the requesting slot and refuses when the current key differs.
    grantSkillTrust: (sessionKey: string | undefined, expectedKey: string) =>
      post('/api/skills/-/trust', { expected_key: expectedKey }, sessionKey).then(j),
    /** Revoke a grant. `path` is optional — omitted revokes this chat's project. */
    revokeSkillTrust: (path?: string, sessionKey?: string) =>
      del('/api/skills/-/trust' + (path ? '?path=' + encodeURIComponent(path) : ''),
          undefined, sessionKey).then(j),
    /** `hash` is the sha256 of `content`, the edit base `updateSkill` sends. */
    skill: (name: string): Promise<{ name: string; content: string; hash: string; eol?: 'crlf' | 'lf' }> =>
      fetch('/api/skills/' + name.split('/').map(encodeURIComponent).join('/')).then(j),
    /** List the file tree under a skill's directory.  The ``/-/`` separator
     *  disambiguates from a nested skill whose last segment is ``tree``. */
    skillTree: (name: string) => fetch('/api/skills/' + name.split('/').map(encodeURIComponent).join('/') + '/-/tree').then(j),
    /** Read a single file inside a skill's directory by relative path. */
    skillFile: (name: string, relPath: string) =>
      fetch('/api/skills/' + name.split('/').map(encodeURIComponent).join('/') +
            '/-/file?path=' + encodeURIComponent(relPath)).then(j),
    createSkill: (name: string, content: string) => post('/api/skills', { name, content }).then(j),
    /** `baseHash` is the `hash` of the SKILL.md the edit was seeded from. The
     *  server refuses with 409 `content_conflict` if the file on disk differs
     *  from that base, instead of overwriting it. */
    updateSkill: (name: string, content: string, baseHash: string) =>
      put('/api/skills/' + name.split('/').map(encodeURIComponent).join('/'),
          { content, base_hash: baseHash }).then(j),
    deleteSkill: (name: string) => del('/api/skills/' + name.split('/').map(encodeURIComponent).join('/')).then(j),
    /** Installed Kiro Powers and Agent Plugins, read-only (Customize > Kiro
     *  Powers). Owner-only: anyone else gets 403 `dashboard_owner_required`.
     *  Nothing listed is loaded into a session. */
    agentPlugins: () => get('/api/agent-plugins').then(j) as Promise<AgentPluginsResponse>,
  }

  const curation = {
    // Auto-skill pending queue + lifecycle pin
    skillsPending: () => fetch('/api/skills/-/pending').then(j),
    /** Detail payload carries `script_validation` (`SkillScriptValidation`) so the
     *  review card can warn BEFORE the click that Approve cannot succeed as-is. */
    skillPendingDetail: (slug: string) => fetch('/api/skills/-/pending/' + encodeURIComponent(slug)).then(j),
    /** Throws ApiError on refusal: 404 `pending_skill_not_found`, 409
     *  `live_skill_exists`, 422 `script_validation_failed` (body carries a
     *  `report` of `{file: [findings]}`), 409 `pending_skill_changed` (the
     *  candidate moved since the read whose `content_sha256` is sent here),
     *  409 `pending_approval_refused`. */
    approvePendingSkill: (slug: string, contentSha256: string) =>
      post('/api/skills/-/pending/' + encodeURIComponent(slug) + '/approve', { content_sha256: contentSha256 }).then(j),
    /** `contentSha256`, when the card has read the candidate, makes the server
     *  dismiss only those bytes: 409 `pending_skill_changed` if it moved since. */
    dismissPendingSkill: (slug: string, contentSha256?: string) =>
      post(
        '/api/skills/-/pending/' + encodeURIComponent(slug) + '/dismiss',
        contentSha256 ? { content_sha256: contentSha256 } : {},
      ).then(j),
    dismissAllPendingSkills: (slugs: string[]) => post('/api/skills/-/pending/-/dismiss-all', { slugs }).then(j),
    /** Pending-vs-live overlap clusters for the Skills tab audit modal and the
     *  per-row "Related skills" hint. Read-only. */
    skillsAudit: () => get('/api/skills/-/audit').then(j),
    pinSkill: (name: string, pinned: boolean) => post('/api/skills/-/pin', { name, pinned }).then(j),
    /** Opt a skill in/out of full-body injection when its triggers match.
     *  `inject: false` reduces the skill to a one-line pointer on a match. */
    setSkillInjectOnTrigger: (name: string, inject: boolean) =>
      post('/api/skills/-/inject-on-trigger', { name, inject }).then(j),
    /** Shipped skills the user deleted. They stay deleted across gateway
     *  restarts and updates until restored. */
    uninstalledBuiltinSkills: () =>
      get('/api/skills/-/uninstalled').then(j) as Promise<{ uninstalled: string[] }>,
    /** Reinstall a deleted shipped skill. Throws ApiError 404 `not_uninstalled`. */
    restoreBuiltinSkill: (name: string) => post('/api/skills/-/restore-builtin', { name }).then(j),
    skillVersions: (name: string) =>
      get('/api/skills/' + name.split('/').map(encodeURIComponent).join('/') + '/-/versions')
        .then(j) as Promise<SkillVersionsResponse>,
    skillVersion: (name: string, version: number) =>
      get('/api/skills/' + name.split('/').map(encodeURIComponent).join('/') + '/-/versions/' + version)
        .then(j) as Promise<SkillVersionDetail>,
    /** Put a saved version back; the live text is saved as a new version first.
     *  Throws ApiError 409 `content_conflict` when the live text or the text to
     *  write changed after the read whose hashes are sent here. */
    restoreSkillVersion: (name: string, version: number, detail: SkillVersionDetail) =>
      post('/api/skills/-/restore-version', {
        name,
        version,
        base_hash: detail.base_hash,
        restored_hash: detail.restored_hash,
      }).then(j) as Promise<{ ok: true; saved_as: number; version: number }>,
    /** Context budget: cost data for the skill control plane. */
    skillsBudget: () => get('/api/skills/-/budget').then(j) as Promise<import('../../types').SkillBudgetResponse>,
    /** Multi-provider skill discovery (skills.sh, etc.). An empty query with
     *  `featured` returns the bundled featured skills. */
    discoverSkills: (query: string, opts?: { provider?: string; limit?: number; featured?: boolean }) =>
      get(`/api/skills/-/discover?q=${encodeURIComponent(query)}${opts?.provider ? `&provider=${opts.provider}` : ''}${opts?.limit ? `&limit=${opts.limit}` : ''}${opts?.featured ? '&featured=1' : ''}`).then(j) as Promise<import('../../types').DiscoverSkillsResponse>,
    /** Preview a skill's description, full SKILL.md, and bundle manifest before installing */
    previewDiscoveredSkill: (provider: string, id: string) =>
      get(`/api/skills/-/discover/preview?provider=${encodeURIComponent(provider)}&id=${encodeURIComponent(id)}`).then(j) as Promise<import('../../types').DiscoverSkillPreview>,
    /** Install a skill from a provider by ID. Throws ApiError(409) `exists` when already installed and
     *  overwrite is not set, and 409 `bundle_changed` when `bundleSha256` (the preview's) no longer matches. */
    installDiscoveredSkill: (provider: string, skillId: string, opts?: { name?: string; overwrite?: boolean; bundleSha256?: string }) =>
      post('/api/skills/-/discover/install', { provider, skill_id: skillId, name: opts?.name, overwrite: opts?.overwrite, bundle_sha256: opts?.bundleSha256 }).then(j) as Promise<import('../../types').DiscoverInstallResult>,
  }

  return { library, curation }
}
